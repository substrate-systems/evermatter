# Evermatter — multi-stage container image.
#
# Five final targets share this one file:
#   lean (target `lean`, DEFAULT — base deps only, no torch, no model download)
#   ml   (target `ml`   — the `embeddings` extra, CPU-only torch, no CUDA runtime)
#   cuda (target `cuda` — the `embeddings` extra, CUDA-capable torch, CPU-default at idle)
#   cloud (target `cloud` — Evermatter Cloud cell runtime, derived from `cell-runtime`)
#   protected-executor (target `protected-executor` — the platform's restore-permission executor, no cell runtime)
#
# `lean` is intentionally the LAST stage in this file: `docker build .` / `docker
# buildx build .` with no `--target` builds the final stage in the file, and lean
# is meant to be that zero-argument default (matches the stdio one-liner's
# zero-Python, zero-model-download onboarding promise — see docs/docker.md).
# Build `ml` explicitly with `--target ml` (or pull the published `:ml` tag).
# Build `cuda` explicitly with `--target cuda` (or pull the published `:cuda` tag).
#
# Every stage builds from the checked-out source tree (COPY src/ pyproject.toml
# uv.lock), never a published PyPI wheel — see design.md D1.

ARG UV_VERSION=0.11.28

# COPY --from does not support ARG expansion; a global-scope FROM alias does
# (buildx's documented workaround), so the pin lives in one place above.
FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

########################################################################
# builder-lean — base dependencies only, installed from local source.
# Never touches pyproject.toml's cu132 (CUDA) torch index: `uv sync` here
# only resolves the base `dependencies = [...]` list, which has no torch.
########################################################################
FROM python:3.12-slim AS builder-lean
COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app
# Deterministic, reproducible build: install the venv at a fixed path, never
# let uv silently download its own Python (python:3.12-slim already has one),
# and copy (not hardlink) into the venv so it survives the COPY --from into a
# later stage cleanly.
#
# UV_COMPILE_BYTECODE: every install in this stage and in the builders on top of it
# also writes the .pyc files. The cell and executor images never write them later,
# so without this each start compiles all the source again. uv records each source's
# size and modification time, which a COPY between stages keeps, so a source that is
# edited in a derived image still wins over its old .pyc.
ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy

# Matches .dockerignore's allowlist exactly — nothing else is needed to build.
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src/ src/

RUN uv sync --frozen --no-dev --no-editable

########################################################################
# heif-lgpl — the HEIC reader of the images that decode photos (`ml`, `cuda` and
# `cloud`): libheif and libde265 built from their release sources, decode only, and
# the Python binding built against them (change `adopt-fair-source-licence`, D4).
#
# The PyPI `pillow-heif` wheel, which a pip installation gets, bundles x265, which is
# GPL. Its source is BSD-3-Clause and needs no encoder. libheif gets one codec, the libde265 HEVC
# decoder. Every other codec that its build turns on by default is off here, so no
# library in the build environment can add one: no encoder, no uncompressed codec, no
# plug-in loading. What libheif still lists as the encoder `mask` is its own writer of
# region masks, which it always holds.
#
# The binding is the `pillow-heif` release that uv.lock selects; a test compares them. Its
# source refuses to compile against a libheif older than 1.23.7.
#
# libheif and libde265 (LGPL-3.0-or-later) stay separate .so files under
# /opt/heif-lgpl/lib, found through ld.so.conf.d, so a user can replace them. /rootfs is
# the overlay that the images copy: those libraries, their licences and source pointer,
# and the loader entry. /wheels holds the binding, which bundles no library.
#
# Library releases are ours to track. LIBHEIF_SHA256 and LIBDE265_SHA256 are the
# checksums of the .tar.gz files on the makers' GitHub release pages, which publish no
# signature beside them; conda-forge's recipes for both libraries pin the same values.
# PILLOW_HEIF_SHA256 is the digest that PyPI publishes for the source distribution.
# scripts/check-heif-codec.py holds the lowest libheif and libde265 an image may load.
########################################################################
FROM python:3.12-slim AS heif-lgpl

ARG LIBDE265_VERSION=1.1.3
ARG LIBDE265_SHA256=554228bd17788c99a7e63b37ab5634722190e6e2bf60c1dcb01cef328e133905
ARG LIBHEIF_VERSION=1.23.7
ARG LIBHEIF_SHA256=f7483e818503ea6224c8863e4a56ac02c7089021a98472c811c12aa19faf2475
ARG PILLOW_HEIF_VERSION=1.9.0
ARG PILLOW_HEIF_SHA256=8a13d15106c9dbbd66a65966edee2ee0de3950c18dc3ea42912442cda803ea4c
ARG SETUPTOOLS_VERSION=84.2.1

RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential cmake ninja-build pkg-config \
 && rm -rf /var/lib/apt/lists/*

# BuildKit fetches each release and fails the build when its SHA-256 differs.
ADD --checksum=sha256:${LIBDE265_SHA256} https://github.com/strukturag/libde265/releases/download/v${LIBDE265_VERSION}/libde265-${LIBDE265_VERSION}.tar.gz /src/
ADD --checksum=sha256:${LIBHEIF_SHA256} https://github.com/strukturag/libheif/releases/download/v${LIBHEIF_VERSION}/libheif-${LIBHEIF_VERSION}.tar.gz /src/
ADD --checksum=sha256:${PILLOW_HEIF_SHA256} https://files.pythonhosted.org/packages/source/p/pillow-heif/pillow_heif-${PILLOW_HEIF_VERSION}.tar.gz /src/

ENV LIBDE265_OPTIONS="-DCMAKE_BUILD_TYPE=Release -DENABLE_ENCODER=OFF -DENABLE_SDL=OFF" \
    LIBHEIF_OPTIONS="-DCMAKE_BUILD_TYPE=Release -DWITH_LIBDE265=ON -DENABLE_PLUGIN_LOADING=OFF -DWITH_UNCOMPRESSED_CODEC=OFF -DWITH_HEADER_COMPRESSION=OFF -DWITH_X265=OFF -DWITH_X264=OFF -DWITH_OpenH264_DECODER=OFF -DWITH_AOM_DECODER=OFF -DWITH_AOM_ENCODER=OFF -DWITH_LIBSHARPYUV=OFF -DWITH_EXAMPLES=OFF -DWITH_GDK_PIXBUF=OFF -DBUILD_TESTING=OFF -DBUILD_DOCUMENTATION=OFF"
RUN cd /src \
 && for archive in *.tar.gz; do tar -xzf "${archive}"; done \
 && cmake -G Ninja -S libde265-${LIBDE265_VERSION} -B build-libde265 \
      -DCMAKE_INSTALL_PREFIX=/opt/heif-lgpl -DCMAKE_INSTALL_LIBDIR=lib ${LIBDE265_OPTIONS} \
 && cmake --build build-libde265 \
 && cmake --install build-libde265 \
 && cmake -G Ninja -S libheif-${LIBHEIF_VERSION} -B build-libheif \
      -DCMAKE_INSTALL_PREFIX=/opt/heif-lgpl -DCMAKE_INSTALL_LIBDIR=lib \
      -DCMAKE_PREFIX_PATH=/opt/heif-lgpl ${LIBHEIF_OPTIONS} \
 && cmake --build build-libheif \
 && cmake --install build-libheif

# LICENSES_bundled.txt describes the PyPI wheels, which carry x265. This wheel bundles
# nothing, so the file would be false in it.
RUN pip install --no-cache-dir "setuptools==${SETUPTOOLS_VERSION}" \
 && rm /src/pillow_heif-${PILLOW_HEIF_VERSION}/LICENSES_bundled.txt \
 && PKG_CONFIG_PATH=/opt/heif-lgpl/lib/pkgconfig \
    pip wheel --no-cache-dir --no-deps --no-build-isolation -w /wheels /src/pillow_heif-${PILLOW_HEIF_VERSION}

# The runtime keeps the two shared libraries only: no headers, tools, pkg-config files
# or development symlinks.
RUN mkdir -p /rootfs/opt/heif-lgpl/lib /rootfs/etc/ld.so.conf.d /rootfs/usr/share/doc/heif-lgpl \
 && cp -a /opt/heif-lgpl/lib/libheif.so.* /opt/heif-lgpl/lib/libde265.so.* /rootfs/opt/heif-lgpl/lib/ \
 && echo /opt/heif-lgpl/lib > /rootfs/etc/ld.so.conf.d/heif-lgpl.conf \
 && cp /src/libheif-${LIBHEIF_VERSION}/COPYING /rootfs/usr/share/doc/heif-lgpl/COPYING.libheif \
 && cp /src/libde265-${LIBDE265_VERSION}/COPYING /rootfs/usr/share/doc/heif-lgpl/COPYING.libde265 \
 && cat > /rootfs/usr/share/doc/heif-lgpl/README.md <<NOTICE
# HEIC decoder libraries (LGPL-3.0-or-later)

The HEIC reader in this image runs against libheif ${LIBHEIF_VERSION} and libde265 ${LIBDE265_VERSION}.
The libraries are the separate files libheif.so.* and libde265.so.* in
/opt/heif-lgpl/lib. The loader finds them through /etc/ld.so.conf.d/heif-lgpl.conf.

- Licence: LGPL version 3 or later. COPYING.libheif and COPYING.libde265, next to this
  file, hold its text and the text of the GPL version 3 that it refers to.
- Source of libheif: https://github.com/strukturag/libheif/releases/download/v${LIBHEIF_VERSION}/libheif-${LIBHEIF_VERSION}.tar.gz,
  unmodified. Its SHA-256 is ${LIBHEIF_SHA256}.
- Source of libde265: https://github.com/strukturag/libde265/releases/download/v${LIBDE265_VERSION}/libde265-${LIBDE265_VERSION}.tar.gz,
  unmodified. Its SHA-256 is ${LIBDE265_SHA256}.
- Build: decode only. No encoder, no uncompressed codec and no plug-in loading. The
  CMake options are:
  libde265: ${LIBDE265_OPTIONS}
  libheif: ${LIBHEIF_OPTIONS}
- Replace a library: rebuild it from that source with the same options, install it in
  /opt/heif-lgpl/lib, and run ldconfig.
- The Python binding is pillow-heif ${PILLOW_HEIF_VERSION} (BSD-3-Clause), built from its PyPI source
  distribution, whose SHA-256 is ${PILLOW_HEIF_SHA256}. LICENSES_bundled.txt is
  left out of it, because that file describes the libraries inside the PyPI wheels and
  this wheel bundles none. Its licence file is in the pillow_heif distribution's
  dist-info directory in /app/.venv.
NOTICE

########################################################################
# builder-ml — adds the `embeddings` extra (hybrid search) with CPU-only
# torch. See design.md D2 for the full rationale; summary:
#
# pyproject.toml pins `[tool.uv.sources] torch = [{ index = "pytorch-cu132",
# marker = "sys_platform == 'win32' or sys_platform == 'linux'" }]`. This
# container's platform IS Linux, so a plain `uv sync --extra embeddings` here
# would resolve torch against the cu132 (CUDA 13.2) index — multi-GB CUDA
# wheels baked into an image with no CUDA runtime and no GPU. Instead:
#
#   1) `uv pip install torch --index-url .../cpu` — the CPU-only wheel from
#      an explicit index, bypassing [tool.uv.sources] entirely.
#   2) `uv pip install ".[embeddings]"` — the rest of the extra. `uv pip`
#      (unlike `uv sync`/`uv add`) does NOT consult [tool.uv.sources] or
#      [tool.uv.index], so it does not re-resolve/reinstall torch against the
#      CUDA index; the already-installed CPU wheel satisfies the `torch>=2.12`
#      requirement.
#
# If a future pyproject.toml edit changes the `embeddings` extra's torch pin
# in a way the pinned CPU wheel below can no longer satisfy, step 2 fails
# loudly (version conflict) — see design.md's Risks section before changing
# either the extra or this Dockerfile.
########################################################################
FROM builder-lean AS builder-ml
# The release emulates this image's arm64 build, and compiling torch and its companions
# there would hold every release up. Packages this stage leaves alone keep their bytecode;
# the ones it installs, evermatter included, are compiled on first use, as before.
ENV UV_COMPILE_BYTECODE=0
RUN uv pip install --python /app/.venv/bin/python "torch>=2.12" --index-url https://download.pytorch.org/whl/cpu \
 && uv pip install --python /app/.venv/bin/python ".[embeddings]"
# The extra installs the PyPI wheel, which carries x265. The `heif-lgpl` stage's build replaces it.
RUN --mount=type=bind,from=heif-lgpl,source=/wheels,target=/wheels \
    uv pip uninstall --python /app/.venv/bin/python pillow-heif \
 && uv pip install --python /app/.venv/bin/python --no-cache --no-deps /wheels/pillow_heif-*.whl

########################################################################
# builder-cuda — adds the `embeddings` extra with CUDA-capable torch.
#
# This is intentionally separate from `ml`: the CPU image stays portable and
# small, while this image carries the NVIDIA/CUDA torch wheel for Linux hosts
# that run Docker with the NVIDIA container runtime. CUDA capability still does
# NOT imply CUDA residency: Evermatter's default `normal` mode selects CPU unless the
# user opts into performance mode or an explicit CUDA device.
########################################################################
FROM builder-lean AS builder-cuda
RUN uv pip install --python /app/.venv/bin/python "torch>=2.12" --index-url https://download.pytorch.org/whl/cu132 \
 && uv pip install --python /app/.venv/bin/python ".[embeddings]"
# The extra installs the PyPI wheel, which carries x265. The `heif-lgpl` stage's build replaces it.
RUN --mount=type=bind,from=heif-lgpl,source=/wheels,target=/wheels \
    uv pip uninstall --python /app/.venv/bin/python pillow-heif \
 && uv pip install --python /app/.venv/bin/python --no-cache --no-deps /wheels/pillow_heif-*.whl

########################################################################
# builder-hosted — builder-lean plus ONNX Runtime and the embedding weights
# resolved at BUILD time into the image itself.
#
# A hosted cell runs under a default-deny NetworkPolicy with no egress rules
# and a read-only root filesystem. It therefore cannot download a model, and
# has nowhere writable to cache one if it could. Any weight the cell needs
# must already be a layer, or the `embeddings` grant produces a cell that
# advertises semantic recall and fails on first use.
#
# This stage builds from `builder-lean`, NOT `builder-ml`: the hosted lane
# serves the same bi-encoder through ONNX Runtime, which imports ~40 MiB
# against torch's ~400 and holds a materially smaller peak. Peak per cell is
# what decides how many tenants a node carries, so torch's absence here is the
# capacity argument, not a packaging preference. It is only possible in this
# lane — the reranker and CLIP are sentence-transformers models, and the hosted
# stage withholds both (EVERMATTER_DISABLE_RANKING; CLIP belongs to `vision`).
#
# Only the bi-encoder is fetched, and only in the form the runtime reads.
########################################################################
FROM builder-lean AS builder-hosted
# Install the lean ONNX environment shared by Cloud, without fetching a model.
RUN uv pip install --python /app/.venv/bin/python ".[embeddings-onnx]" \
 && /app/.venv/bin/python -c "import importlib.util; assert importlib.util.find_spec('torch') is None, 'torch reached the cell environment'"

########################################################################
# builder-cloud-model — the multilingual recall model a cloud cell encodes
# with: bge-m3's pinned int8 artefact and its tokenizer, the model a personal
# server runs. Fetched through the same backend, then loaded once more with
# the network closed. It
# fetches into a root of its own, so the cloud stage copies bge-m3 alone: a
# cloud cell never loads the English model, and re-embeds a legacy sidecar
# with bge-m3.
########################################################################
FROM builder-hosted AS builder-cloud-model
ENV HF_HOME=/opt/exomem-cloud-models \
    EVERMATTER_RECALL_MODEL=BAAI/bge-m3
# The pinned multilingual export may need int8 quantization. ONNX's graph
# builder stays in this build stage; the cloud runtime copies only its models.
RUN uv pip install --python /app/.venv/bin/python "onnx>=1.17" \
 && EVERMATTER_EMBED_BACKEND=onnx /app/.venv/bin/python -c "\
from evermatter.embeddings import MODEL_NAME; \
from evermatter import embedding_backend as backend; \
backend.load_encoder(MODEL_NAME, backend=backend.ONNX); \
print('fetched', MODEL_NAME)" \
 && HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 EVERMATTER_EMBED_BACKEND=onnx \
    /app/.venv/bin/python -c "\
from evermatter.embeddings import MODEL_NAME; \
from evermatter import embedding_backend as backend, recall_space; \
encoder = backend.load_encoder(MODEL_NAME, backend=backend.ONNX); \
v = encoder.encode(['offline load gate'], batch_size=1); \
assert v.shape == (1, recall_space.declared_dim(MODEL_NAME)), v.shape; \
print('offline load verified', MODEL_NAME, v.shape)"

########################################################################
# av-lgpl — PyAV built against an LGPL-only, decode-only FFmpeg (change
# `adopt-fair-source-licence`, D5). Only the `cloud` stage installs PyAV.
#
# The PyPI `av` wheel declares BSD-3-Clause, but it bundles an FFmpeg linked with
# libx264 and libx265, which are GPL. An image that carries that wheel conveys GPL
# code. Evermatter only decodes audio and video; no module opens a container for
# writing, adds a stream or encodes. This stage therefore builds the pinned FFmpeg
# release from its source tarball with no `--enable-gpl` and no `--enable-nonfree`
# (configure refuses any GPL component without them), with no encoder or muxer,
# and then builds the PyAV release that uv.lock pins against it. FFmpeg's own H.264,
# HEVC, AAC, MP3, Opus and Vorbis decoders are LGPL. libdav1d (BSD-2-Clause) decodes
# AV1 as the wheel's FFmpeg did; the Debian package supplies it.
#
# `--disable-network`: the decode paths read local files and held originals, the
# preview child already runs with `protocol_whitelist=none`, and a cell has no egress.
#
# The FFmpeg shared libraries stay separate .so files under /opt/ffmpeg-lgpl/lib,
# found through ld.so.conf.d, so a user can replace them. /rootfs is the overlay the
# `cloud` stage copies: those libraries, their licence and source pointer under
# /usr/share/doc/ffmpeg-lgpl (where the image's apt packages keep their notices),
# and the loader entry. /wheels holds the PyAV wheel.
#
# FFmpeg security releases are ours to track: bump FFMPEG_VERSION and FFMPEG_SHA256
# together (the checksum of the release's .tar.xz, after its .asc verifies against
# the FFmpeg release signing key, fingerprint FCF986EA15E6E293A5644F10B4322F04D67658D8).
# PyAV's own build requirements are pinned below, because the wheel is compiled here.
# If PyAV publishes an official LGPL-only wheel, this stage goes away.
########################################################################
# The PyAV requirement alone, with its version and hashes from the lock. A
# `COPY --from` is keyed by file content, so the PyAV wheel below rebuilds only
# when this requirement changes, not on every lock or version bump.
FROM python:3.12-slim AS av-requirement
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /lock
COPY pyproject.toml uv.lock ./
RUN uv export --frozen --no-dev --no-emit-project --extra frame-codecs --output-file all.txt \
 && awk '/^av==/ { found = 1 } found { print } found && !/\\$/ { exit }' all.txt > av.txt \
 && test -s av.txt

FROM python:3.12-slim AS av-lgpl

ARG FFMPEG_VERSION=8.1.4
ARG FFMPEG_SHA256=8155bdaf6640bfcec206d543a152832d1737a225eb64edf7d9e4f912f0f04bac
ARG CYTHON_VERSION=3.3.1
ARG SETUPTOOLS_VERSION=84.2.1

RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential nasm pkg-config xz-utils zlib1g-dev libdav1d-dev \
 && rm -rf /var/lib/apt/lists/*

# BuildKit fetches the release and fails the build when its SHA-256 differs.
ADD --checksum=sha256:${FFMPEG_SHA256} https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz /src/
RUN tar -xJf /src/ffmpeg-${FFMPEG_VERSION}.tar.xz -C /src \
 && cd /src/ffmpeg-${FFMPEG_VERSION} \
 && ./configure \
      --prefix=/opt/ffmpeg-lgpl \
      --enable-shared --disable-static \
      --disable-autodetect --disable-programs --disable-doc \
      --disable-encoders --disable-muxers --disable-network \
      --disable-indevs --disable-outdevs \
      --enable-zlib --enable-libdav1d \
 && make -j4 \
 && make install \
 && mkdir -p /rootfs/usr/share/doc/ffmpeg-lgpl \
 && cp COPYING.LGPLv2.1 LICENSE.md /rootfs/usr/share/doc/ffmpeg-lgpl/

# The version and hashes come from the lock, so PyAV cannot drift from what uv.lock
# selects; pip refuses an sdist whose hash is not in that list, and `--no-binary`
# keeps the PyPI wheel out.
WORKDIR /lock
COPY --from=av-requirement /lock/av.txt ./
RUN pip install --no-cache-dir "cython==${CYTHON_VERSION}" "setuptools==${SETUPTOOLS_VERSION}" \
 && PKG_CONFIG_PATH=/opt/ffmpeg-lgpl/lib/pkgconfig \
    pip wheel --no-cache-dir --no-deps --no-build-isolation --no-binary av --require-hashes -r av.txt -w /wheels

# The runtime keeps the shared libraries only: no headers, pkg-config files or
# development symlinks.
RUN CONFIGURE_LINE="$(sed -n 's/^#define FFMPEG_CONFIGURATION "\(.*\)"$/\1/p' /src/ffmpeg-${FFMPEG_VERSION}/config.h)" \
 && test -n "${CONFIGURE_LINE}" \
 && mkdir -p /rootfs/opt/ffmpeg-lgpl /rootfs/etc/ld.so.conf.d \
 && cp -a /opt/ffmpeg-lgpl/lib /rootfs/opt/ffmpeg-lgpl/lib \
 && rm -rf /rootfs/opt/ffmpeg-lgpl/lib/pkgconfig /rootfs/opt/ffmpeg-lgpl/lib/*.so \
 && echo /opt/ffmpeg-lgpl/lib > /rootfs/etc/ld.so.conf.d/ffmpeg-lgpl.conf \
 && cat > /rootfs/usr/share/doc/ffmpeg-lgpl/README.md <<NOTICE
# FFmpeg shared libraries (LGPL-2.1-or-later)

The PyAV audio and video decoder in this image runs against FFmpeg ${FFMPEG_VERSION}.
The libraries are the separate files /opt/ffmpeg-lgpl/lib/libav*.so.* and
libsw*.so.*. The loader finds them through /etc/ld.so.conf.d/ffmpeg-lgpl.conf.

- Licence: LGPL version 2.1 or later, in COPYING.LGPLv2.1 next to this file.
  LICENSE.md is FFmpeg's own licence guide.
- Source: https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz, unmodified.
  Its SHA-256 is ${FFMPEG_SHA256}.
- Build: configured without --enable-gpl, --enable-nonfree and --enable-version3,
  and with no encoder, muxer or network protocol. The exact configure line,
  which libavutil also reports through avutil_configuration(), is:
  ${CONFIGURE_LINE}
- Replace a library: rebuild it from that source with the same configure line,
  install it in /opt/ffmpeg-lgpl/lib, and run ldconfig.
- AV1 decoding uses libdav1d (BSD-2-Clause) from the Debian package libdav1d7;
  its notice is /usr/share/doc/libdav1d7/copyright.
- PyAV is BSD-3-Clause. Its licence file is in the av distribution's dist-info
  directory in /app/.venv. It was built from the PyPI source distribution that
  uv.lock pins.
NOTICE

########################################################################
# restic-fetch — the static restic binary for the cloud image's backup and
# restore Jobs (design D8). Fetched and verified in its own small stage, not
# the final `cloud` image, so no curl/bzip2/apt residue ships in the runtime
# layer that the image-pin admission policy trusts.
#
# The cloud image is published for linux/amd64 and linux/arm64. BuildKit sets
# TARGETARCH to the platform being built, which names the matching restic
# release asset; each asset has its own digest from that release's SHA256SUMS.
# The case below is closed over the platforms the release publishes: any other
# architecture fails the build instead of shipping a binary that cannot run.
# The final `restic version` runs the binary in this stage, which runs on the
# target platform. On a native build, as in the release and the pull-request
# check, a binary for another architecture fails here rather than in a
# tenant's first backup Job.
########################################################################
FROM debian:bookworm-slim AS restic-fetch
ARG TARGETARCH
ARG RESTIC_VERSION=0.19.1
ARG RESTIC_SHA256_AMD64=f415415624dcc452f2a02b8c33641791a8c6d6d3b65bbb3543fcf9a25151585c
ARG RESTIC_SHA256_ARM64=a5f64aaab53d51e311fa3829124c5b703f2d14cf187d8640b6be3b2b49376465
RUN case "${TARGETARCH}" in \
      amd64) restic_sha256="${RESTIC_SHA256_AMD64}" ;; \
      arm64) restic_sha256="${RESTIC_SHA256_ARM64}" ;; \
      *) echo "restic-fetch: no pinned restic for architecture '${TARGETARCH}'" >&2; exit 1 ;; \
    esac \
 && apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl bzip2 \
 && rm -rf /var/lib/apt/lists/* \
 && curl -fsSL --retry 4 --retry-all-errors -o /tmp/restic.bz2 \
      "https://github.com/restic/restic/releases/download/v${RESTIC_VERSION}/restic_${RESTIC_VERSION}_linux_${TARGETARCH}.bz2" \
 && echo "${restic_sha256}  /tmp/restic.bz2" | sha256sum -c - \
 && bunzip2 /tmp/restic.bz2 \
 && chmod 755 /tmp/restic \
 && mv /tmp/restic /usr/local/bin/restic \
 && /usr/local/bin/restic version

########################################################################
# Final: ml (target `ml`). Fresh slim base — no build tooling, no uv, no
# source tree — just the populated venv. HF_HOME pins the downloaded
# embedding/CLIP model weights under the declared /data volume so they
# persist across restarts instead of re-downloading into an ephemeral layer.
########################################################################
FROM python:3.12-slim AS ml
COPY --from=builder-ml /app/.venv /app/.venv
COPY LICENSE /LICENSE
COPY --from=heif-lgpl /rootfs/ /
RUN ldconfig
# The HEIC reader's own check: it decodes a sample and prints the libraries it loaded.
RUN --network=none \
    --mount=type=bind,source=scripts/check-heif-codec.py,target=/heif-gate.py \
    --mount=type=bind,source=tests/fixtures/media-samples/ocr-eng.heic,target=/heif-sample.heic \
    HOME=/tmp /app/.venv/bin/python -B /heif-gate.py /heif-sample.heic /opt/heif-lgpl/lib

ENV PATH=/app/.venv/bin:$PATH \
    EVERMATTER_KEEP_VAULT_IN_FILES=1 \
    EVERMATTER_HOST=0.0.0.0 \
    EVERMATTER_LOG_DIR=/data/logs \
    HF_HOME=/data/hf \
    EVERMATTER_CONTAINER_VARIANT=ml

LABEL org.opencontainers.image.source="https://github.com/substrate-systems/evermatter" \
      org.opencontainers.image.licenses="FSL-1.1-ALv2 AND Apache-2.0" \
      org.opencontainers.image.description="Evermatter — local knowledge substrate for owned markdown/Obsidian vaults, exposed through MCP, REST, and CLI (ml: hybrid embeddings + CLIP search, CPU-only torch, no GPU)"

# No HEALTHCHECK here by design (design.md D5) — a Dockerfile-level HEALTHCHECK
# would run unconditionally, including for `--transport stdio`, where there is
# no HTTP server to probe. The healthcheck lives in compose.yaml instead, where
# it only applies to the long-running HTTP deployment.
VOLUME /data
EXPOSE 8765
ENTRYPOINT ["evermatter"]
CMD ["--transport", "http", "--port", "8765"]

########################################################################
# Final: cuda (target `cuda`). Fresh slim base — no build tooling, no uv, no
# source tree — just the populated venv. The image is CUDA-capable but remains
# CPU-default at idle via Evermatter's mode resolver. NVIDIA_* env vars are hints
# consumed by the NVIDIA container runtime; without that runtime, doctor reports
# CUDA unavailable and the service degrades to CPU.
########################################################################
FROM python:3.12-slim AS cuda
COPY --from=builder-cuda /app/.venv /app/.venv
COPY LICENSE /LICENSE
COPY --from=heif-lgpl /rootfs/ /
RUN ldconfig
# The HEIC reader's own check: it decodes a sample and prints the libraries it loaded.
RUN --network=none \
    --mount=type=bind,source=scripts/check-heif-codec.py,target=/heif-gate.py \
    --mount=type=bind,source=tests/fixtures/media-samples/ocr-eng.heic,target=/heif-sample.heic \
    HOME=/tmp /app/.venv/bin/python -B /heif-gate.py /heif-sample.heic /opt/heif-lgpl/lib

ENV PATH=/app/.venv/bin:$PATH \
    EVERMATTER_KEEP_VAULT_IN_FILES=1 \
    EVERMATTER_HOST=0.0.0.0 \
    EVERMATTER_LOG_DIR=/data/logs \
    HF_HOME=/data/hf \
    EVERMATTER_CONTAINER_VARIANT=cuda \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility

LABEL org.opencontainers.image.source="https://github.com/substrate-systems/evermatter" \
      org.opencontainers.image.licenses="FSL-1.1-ALv2 AND Apache-2.0" \
      org.opencontainers.image.description="Evermatter — local knowledge substrate for owned markdown/Obsidian vaults, exposed through MCP, REST, and CLI (cuda: hybrid embeddings + CLIP search, CUDA-capable torch, CPU-default at idle)"

# No HEALTHCHECK here by design — a Dockerfile-level HEALTHCHECK would run
# unconditionally, including for `--transport stdio`, where there is no HTTP
# server to probe. The healthcheck lives in compose.yaml instead.
VOLUME /data
EXPOSE 8765
ENTRYPOINT ["evermatter"]
CMD ["--transport", "http", "--port", "8765"]

########################################################################
# cell-runtime — the base of the cloud image, which adds its own model. The
# platform mounts only the bound vault/state/log roots plus native
# Secret/operator projections. Kubernetes supplies readOnlyRootFilesystem; this image supplies
# the matching fixed runtime identity and avoids bytecode writes to the image
# layer.
#
# The cell image carries the embedding runtime and pre-baked weights, not the lean venv:
# a paying tenant gets the same semantic recall as the free local runtime.
# The cell has no egress and no writable root, so the weights are a read-only
# image layer under HF_HOME and the hub client is pinned offline — an
# accidental fetch must fail loudly at load rather than hang a tenant query
# against a blocked NetworkPolicy until the client's deadline.
#
# MALLOC_ARENA_MAX=2 bounds glibc's per-thread arenas, whose freed-but-held
# high-water otherwise grows with the thread count and never returns to the
# OS; the runtime also calls malloc_trim(0) after model reaps and derived
# drain batches. The cloud stage inherits both.
########################################################################
FROM python:3.12-slim AS cell-runtime
COPY --from=builder-hosted /app/.venv /app/.venv
COPY LICENSE /LICENSE
# The base image ships its standard library without bytecode, and uv compiles only what it installs.
RUN python -m compileall -q -x site-packages /usr/local/lib/python3.12

ARG EVERMATTER_RELEASE_BUILD_TIME
RUN test -n "$EVERMATTER_RELEASE_BUILD_TIME" \
 && groupadd --gid 10001 exomem \
 && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin exomem

ENV PATH=/app/.venv/bin:$PATH \
    EVERMATTER_HOST=0.0.0.0 \
    EVERMATTER_RELEASE_BUILD_TIME=${EVERMATTER_RELEASE_BUILD_TIME} \
    HF_HOME=/opt/exomem-models \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    EVERMATTER_DISABLE_RANKING=1 \
    EVERMATTER_EMBED_BACKEND=onnx \
    MALLOC_ARENA_MAX=2 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER 10001:10001
EXPOSE 8765
ENTRYPOINT ["evermatter"]
CMD ["--transport", "http", "--port", "8765"]

########################################################################
# The fixed pack helper runs without a tool download in the protected worker.
########################################################################
FROM --platform=$BUILDPLATFORM golang:1.26.5-bookworm@sha256:53eeac89074db483fdf0ab3be1df32bf6e47562263d2d0d6baa7f26acb4957dd AS export-pack-builder
ARG TARGETOS
ARG TARGETARCH
ENV GOTOOLCHAIN=local
WORKDIR /export-pack
COPY infra/tool-versions.env /tool-versions.env
COPY infra/cloud-export-worker/ ./
RUN --mount=type=cache,target=/go/pkg/mod \
    . /tool-versions.env \
 && test "$(go env GOVERSION)" = "go${GO_VERSION}" \
 && export CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" \
 && go build -mod=readonly -trimpath -buildvcs=false -o /evermatter-export-pack ./cmd/export-pack \
 && go list -mod=readonly -deps -f '{{with .Module}}{{if not .Main}}{{.Path}} {{.Dir}}{{end}}{{end}}' \
      ./cmd/export-pack > /tmp/export-pack-modules \
 && printf 'go %s\n' "$(go env GOROOT)" >> /tmp/export-pack-modules \
 && sort -u /tmp/export-pack-modules | while read -r module directory; do \
      if [ -n "$directory" ]; then \
        for notice in LICENSE NOTICE PATENTS; do \
          if [ -f "$directory/$notice" ]; then \
            install -D -m644 "$directory/$notice" "/export-pack-notices/$module/$notice" || exit 1; \
          fi; \
        done; \
      fi; \
    done

########################################################################
# Build for the image's platform. The engine includes the release version
# and the same vocabulary pack as the worker.
# The compiler is not older than the crate declares (tests/test_container_distribution.py). rustup brings it, because
# the official image of this version is not published yet.
FROM rust:1.100.1-bookworm@sha256:ee8a3230f0354f37138a93947f3e75893448215e160623e125340aa2da114b1d AS cell-read-engine-compiler
ENV RUSTUP_TOOLCHAIN=1.101.0
RUN rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal
WORKDIR /build
COPY native/read-engine/Cargo.toml native/read-engine/Cargo.lock native/read-engine/

# The notices need a tool of their own, which never runs where the engine is compiled. They depend on no source file,
# so a change to the engine builds none of this again. Cargo only asks that the main file is there.
FROM cell-read-engine-compiler AS cell-read-engine-notices
COPY LICENSE ./
COPY src/evermatter/_licenses/Apache-2.0.txt src/evermatter/_licenses/
COPY native/about.hbs native/about.toml native/notices.sh native/
COPY native/read-engine/PORTED.txt native/read-engine/
RUN mkdir native/read-engine/src \
 && touch native/read-engine/src/main.rs \
 && bash native/notices.sh native/read-engine

FROM cell-read-engine-compiler AS cell-read-engine
COPY native/read-engine/pyproject.toml native/read-engine/
COPY src/evermatter/vocabulary/packs/core/note-types.yaml src/evermatter/vocabulary/packs/core/
COPY native/read-engine/src/ native/read-engine/src/
RUN cargo build --release --locked --manifest-path native/read-engine/Cargo.toml

########################################################################
# Final: cloud (target `cloud`). Evermatter Cloud cell runtime (design D1/D2/D8).
#
# Derived from `cell-runtime`: the offline ONNX model environment,
# `EVERMATTER_DISABLE_RANKING` and read-only-root compatibility, with bge-m3 as its
# only pre-baked model (see `recall_space.configured_recall_model`). It adds the
# media engines below; each stays off until cellctl switches it on in a cell
# (EVERMATTER_MEDIA_ENGINES). Cloud mode (`EVERMATTER_CLOUD_CELL=1`) is a
# thin seam over the standalone runtime (D1), so this stage exists to add the
# identity, backup tooling and command the cell pod needs — not a different
# Python environment.
#
# UID/GID 10001 keeps `cell-runtime`'s numeric identity but gets home `/data/host`
# instead of `/nonexistent`: standalone custody resolves under
# `<home>/.local/state/exomem/standalone-host-control-v1` with no code
# override (`authorization_custody._standalone_host_control_root`, D2), so the
# passwd home directory IS the custody root. The pod's `fsGroup: 10001` plus
# this image's explicit UID/GID keep ownership consistent across first start,
# pod replacement and restore.
#
# restic ships baked into the image (not fetched at runtime) because a cloud
# cell's NetworkPolicy grants no runtime egress at all, and every Job that
# touches the volume — init, backup, restore — runs this one digest-pinned
# image under the ValidatingAdmissionPolicy (D4, D8).
########################################################################
FROM cell-runtime AS cloud
COPY --from=cell-read-engine-notices /build/native/read-engine/THIRD-PARTY.txt /usr/share/doc/evermatter-core/
COPY --from=export-pack-builder /evermatter-export-pack /usr/local/bin/evermatter-export-pack
COPY --from=export-pack-builder /export-pack-notices/ /usr/share/doc/evermatter-export-pack/
COPY --from=restic-fetch /usr/local/bin/restic /usr/local/bin/restic
COPY --from=builder-cloud-model /opt/exomem-cloud-models /opt/exomem-models
USER root
RUN --mount=from=cell-read-engine,source=/build/native/read-engine/target/release,target=/engine \
    destination="$(python -c 'from evermatter.read_engine_client import engine_binary; print(engine_binary())')" \
 && install -D -m755 /engine/evermatter-read "$destination" \
 && test "$("$destination" --version)" = "evermatter-read $(python -c 'import evermatter; print(evermatter.__version__)')"
RUN usermod --home /data/host exomem \
 && apt-get update \
 && apt-get install -y --no-install-recommends age libdav1d7 \
 && rm -rf /var/lib/apt/lists/*

# Media engines (change `add-cloud-multimodal-processing`, design D3–D5).
#
# Tesseract with every script model Debian packages from tessdata, the OSD model,
# and the language packs EVERMATTER_OCR_LANGS names (`+`-separated tessdata names). A
# pack added there needs no code change: OCR reads each pack's script from its own
# data. The same list is the default OCR reads with when a page names no script.
#
# The Python engines are the packages the `media-cpu` extra adds to the venv that
# `cell-runtime` already holds, at the versions and hashes uv.lock pins. The export
# skips every package the venv has, so the serving runtime (onnxruntime, protobuf,
# click) keeps the versions production runs; `--no-deps` stops uv from changing one
# to satisfy a media package, and `uv pip check` fails the build when that leaves a
# requirement unmet. It has no CUDA wheel and no torch; the gate below fails the
# build if either arrives.
#
# PyAV is one exception: the export leaves it out, and the `av-lgpl` stage's wheel
# replaces the PyPI one, so no GPL encoder library reaches the image. That stage's
# FFmpeg libraries and notice come in as an overlay, and `ldconfig` indexes them. The
# HEIC reader is the second exception: the `heif-lgpl` stage's build of pillow-heif,
# libheif and libde265 stands in for the pillow-heif wheel, in the same way.
#
# uv compiles only the packages that a command installs, so UV_COMPILE_BYTECODE
# covers both installs here (see `builder-lean`).
#
# EVERMATTER_OCR_INVENTORY: reading each OCR model's script reads every traineddata
# file (about 350 MB), and every media child is fresh. The gate's first OCR run
# writes that inventory here, read-only at run time, so a child reads one small file.
#
# OMP_THREAD_LIMIT=1: Tesseract otherwise starts one OpenMP thread per host CPU,
# not per cell CPU, and each thread's stack counts against the media child's
# data-segment limit.
ARG EVERMATTER_OCR_LANGS=eng+jpn+jpn_vert+est
# The engines this image claims. The gate needs a passing sample of every media
# kind they serve, so a claimed format cannot ship unproven.
ARG EVERMATTER_MEDIA_SHIPPED_ENGINES=documents,ocr,speech
RUN packs="$(echo "${EVERMATTER_OCR_LANGS}" | tr '+_' ' -' | sed 's/[^ ][^ ]*/tesseract-ocr-&/g')" \
 && apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-osd 'tesseract-ocr-script-*' ${packs} \
 && rm -rf /var/lib/apt/lists/*
COPY --from=av-lgpl /rootfs/ /
COPY --from=heif-lgpl /rootfs/ /
RUN ldconfig
RUN --mount=type=bind,from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,from=builder-lean,source=/app,target=/src,rw \
    --mount=type=bind,from=av-lgpl,source=/wheels,target=/wheels \
    --mount=type=bind,from=heif-lgpl,source=/wheels,target=/heif-wheels \
    export UV_COMPILE_BYTECODE=1 \
 && uv export --project /src --frozen --no-dev --no-emit-project --extra media-cpu --no-emit-package=av --no-emit-package=pillow-heif \
      $(/app/.venv/bin/python -c 'import importlib.metadata as m; print(*{"--no-emit-package=" + d.metadata["Name"] for d in m.distributions()})') \
      --output-file /tmp/media-cpu.txt \
 && uv pip install --python /app/.venv/bin/python --no-cache --require-hashes --no-deps -r /tmp/media-cpu.txt \
 && uv pip install --python /app/.venv/bin/python --no-cache --no-deps /wheels/av-*.whl /heif-wheels/pillow_heif-*.whl \
 && uv pip check --python /app/.venv/bin/python \
 && rm /tmp/media-cpu.txt
ENV EVERMATTER_OCR_DEFAULT_LANGS=${EVERMATTER_OCR_LANGS} \
    EVERMATTER_OCR_INVENTORY=/opt/exomem-ocr/inventory.json \
    OMP_THREAD_LIMIT=1 \
    EVERMATTER_ASR_BACKEND=onnx \
    EVERMATTER_MEDIA_BUDGETS='{"speech":{"anon_mib":1024,"vmdata_mib":5120},"clip":{"anon_mib":256,"vmdata_mib":1792}}'
# The HEIC reader's own check: it decodes a sample and prints the libraries it loaded.
RUN --network=none \
    --mount=type=bind,source=scripts/check-heif-codec.py,target=/heif-gate.py \
    --mount=type=bind,source=tests/fixtures/media-samples/ocr-eng.heic,target=/heif-sample.heic \
    HOME=/tmp /app/.venv/bin/python -B /heif-gate.py /heif-sample.heic /opt/heif-lgpl/lib
# New media artifacts only fetch their pinned publication; a cell never builds them.
RUN HF_HUB_OFFLINE=0 python -c "\
from evermatter.media_models import ensure_media_model; \
from evermatter.face_models import DETECT, EMBED; \
ensure_media_model('image'); ensure_media_model('image-query'); ensure_media_model('speech'); \
ensure_media_model(DETECT); ensure_media_model(EMBED)"
RUN --network=none python -c "\
from evermatter.clip_query import OnnxClipQueryEncoder; \
assert OnnxClipQueryEncoder().encode(['offline query gate']).shape == (1, 512)"
# The image tower must keep the stored vector space: with networking off, it
# reproduces the sentence-transformers vector of a committed photograph.
RUN --network=none \
    --mount=type=bind,source=tests/fixtures/clip,target=/clip-gate \
    python -c "\
import json, numpy as np; from pathlib import Path; from evermatter import embeddings; \
ref = np.asarray(json.loads(Path('/clip-gate/reference.json').read_text())['vector'], dtype=np.float32); \
vec = embeddings.embed_image(Path('/clip-gate/photo.jpg')); \
assert type(embeddings._CLIP_MODEL).__name__ == 'OnnxClipImageEncoder'; \
assert float(vec @ (ref / np.linalg.norm(ref))) >= 0.9999"
# Exercise both pinned face models offline with synthetic pixels.
RUN --network=none python -c "\
import numpy as np; from PIL import Image; \
from evermatter.face_models import EMBED, load; from evermatter.media_models import model_spec; \
models = load(); models.faces(Image.new('RGB', (640, 480))); \
size = model_spec(EMBED)['crop_size']; \
assert models.embedder.embed_crop(np.zeros((size, size, 3), dtype=np.uint8)) is not None"
# The support proof: with networking off, extract a real sample of every format
# the image serves and find its phrase. A format that fails is not shipped.
# The second run is in cell mode, as the image serves. There the script also passes a
# HEIC photo that waits for a newer libheif, so its report must say that it was read.
RUN --network=none \
    --mount=type=bind,source=tests/fixtures/media-samples,target=/samples \
    --mount=type=bind,source=scripts/check-media-samples.py,target=/media-gate.py \
    mkdir -p /opt/exomem-ocr \
 && HOME=/tmp python /media-gate.py /samples "${EVERMATTER_MEDIA_SHIPPED_ENGINES}" \
 && HOME=/tmp EVERMATTER_CLOUD_CELL=1 python /media-gate.py /samples "${EVERMATTER_MEDIA_SHIPPED_ENGINES}" > /tmp/cell-gate.txt \
 && cat /tmp/cell-gate.txt \
 && grep -q '^ok ocr-eng.heic ' /tmp/cell-gate.txt \
 && test -s "${EVERMATTER_OCR_INVENTORY}" \
 && find /tmp -mindepth 1 -delete
# The speech cache proof: with networking off, the pinned decoder's KV cache
# must give the same decode as a full recompute on a long prompt, step for step.
RUN --network=none \
    --mount=type=bind,source=scripts/check-speech-cache.py,target=/cache-gate.py \
    --mount=type=bind,source=tests/fixtures/media-samples/sample.wav,target=/cache-sample.wav \
    HOME=/tmp python /cache-gate.py /cache-sample.wav \
 && find /tmp -mindepth 1 -delete

# EVERMATTER_LOG_DIR: no runtime log ever lands on the tenant volume D8 backs up,
# even without the manifest setting it (design D1.2 "Log directory"). D2's
# writable `/tmp` emptyDir is where this actually lands at runtime. That volume is
# 64 MiB of the cell's own memory, so each log keeps 1 MiB and three older files.
#
# FASTMCP_CHECK_FOR_UPDATES / FASTMCP_SHOW_SERVER_BANNER: a cell's
# NetworkPolicy grants no egress at all, not even DNS (D5), so FastMCP's
# startup update check otherwise stalls every cold start on DNS (measured:
# `/health` up after 24s against 4s with it off). Both names are read by the
# installed `fastmcp.settings.Settings` (`env_prefix="FASTMCP_"`).
#
# EVERMATTER_RECALL_MODEL: a cloud cell encodes recall with the multilingual model
# a personal server runs.
# ORT_DISABLE_TELEMETRY: ORT reads this before import, preventing its device-ID
# database from entering the tenant volume without changing the custody home.
#
# EVERMATTER_DISABLE_CLIP: the image carries the ONNX image tower and the multilingual
# query tower. Image search stays off by default. The cell controller enables it
# for the cell selected for hosted face search.
ENV EVERMATTER_CONTAINER_VARIANT=cloud \
    EVERMATTER_CLOUD_RESOURCE_POLICY=service-v1 \
    EVERMATTER_RECALL_MODEL=BAAI/bge-m3 \
    EVERMATTER_DISABLE_CLIP=1 \
    ORT_DISABLE_TELEMETRY=1 \
    EVERMATTER_LOG_DIR=/tmp/exomem-logs \
    EVERMATTER_LOG_MAX_MB=1 \
    EVERMATTER_LOG_BACKUPS=3 \
    FASTMCP_CHECK_FOR_UPDATES=off \
    FASTMCP_SHOW_SERVER_BANNER=false

# The builder's gate loaded the model at its fetch root. Load the model this
# image names once more where the cell reads it, offline, so a broken copy
# fails the build rather than a tenant's first query. Cloud mode resolves the
# model as a cell does; HOME and the temporary files stay in /tmp, which the
# step empties, so the gate leaves nothing in the image.
RUN HOME=/tmp EVERMATTER_CLOUD_CELL=1 python -c "\
from evermatter.embeddings import MODEL_NAME; \
from evermatter import embedding_backend as backend, recall_space; \
v = backend.load_encoder(MODEL_NAME, backend=backend.ONNX).encode(['image gate'], batch_size=1); \
assert v.shape == (1, recall_space.declared_dim(MODEL_NAME)), v.shape; \
print('image load verified', MODEL_NAME, v.shape)" \
 && find /tmp -mindepth 1 -delete

LABEL org.opencontainers.image.source="https://github.com/substrate-systems/evermatter" \
      org.opencontainers.image.licenses="FSL-1.1-ALv2 AND Apache-2.0" \
      org.opencontainers.image.description="Evermatter — Evermatter Cloud cell runtime (fixed UID/GID 10001, home /data/host, restic-equipped, standalone trust model)"

# No HEALTHCHECK here by design (design.md D5) — see the `ml` stage's comment
# above; cellctl reads readiness from the pod's own probes, not from Docker.
USER 10001:10001
# Probe the packaged child as the serving user without network access.
RUN --network=none --mount=type=tmpfs,target=/tmp HOME=/tmp python - <<'PY'
import asyncio
import tempfile
from pathlib import Path
from evermatter import cell_read_engine, read_engine_client

async def check():
    notices = Path("/usr/share/doc/evermatter-core/THIRD-PARTY.txt").read_text(encoding="utf-8")
    for ported in ("snowballstemmer (", "markdown-it-py and markdown-it ("):
        if ported not in notices:
            raise RuntimeError(f"the engine notices do not name {ported}")
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        engine = cell_read_engine.CellEngine(
            Path(directory) / read_engine_client.SOCKET_NAME,
            binary=read_engine_client.engine_binary, memory_bytes=cell_read_engine.MEMORY_BYTES,
        )
        engine.start()
        try:
            async with asyncio.timeout(engine.ready_seconds):
                while not engine.ready():
                    await asyncio.sleep(0.1)
        finally:
            await engine.stop()

asyncio.run(check())
PY
EXPOSE 8765
ENTRYPOINT ["evermatter"]
CMD ["--transport", "http", "--host", "0.0.0.0", "--port", "8765"]

########################################################################
# Final: protected-executor (target `protected-executor`) — the platform's
# protected executor (contain-cloud-controller-compromise D4), entry point
# `evermatter.cloud_executor_service`.
#
# It is built from the same source and the same release attestation as the cloud
# image and holds none of the cell runtime: the base dependencies and the
# `cloud-executor` extra (asyncpg, botocore, prometheus-client) only, so no torch, ONNX
# runtime, model weights or media engines. It reads storage evidence from the
# Kubernetes API, so it carries no node tooling. The user is fixed at 10001.
########################################################################
FROM builder-lean AS builder-protected-executor
RUN uv sync --frozen --no-dev --no-editable --extra cloud-executor \
 && /app/.venv/bin/python -c "import importlib.util; assert importlib.util.find_spec('torch') is None, 'torch reached the protected executor'"

FROM python:3.12-slim AS protected-executor
COPY --from=builder-protected-executor /app/.venv /app/.venv
COPY LICENSE /LICENSE
RUN groupadd --gid 10001 exomem \
 && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin exomem

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

LABEL org.opencontainers.image.source="https://github.com/substrate-systems/evermatter" \
      org.opencontainers.image.licenses="FSL-1.1-ALv2 AND Apache-2.0" \
      org.opencontainers.image.description="Evermatter Cloud protected executor (fixed UID/GID 10001, no cell runtime)"

USER 10001:10001
EXPOSE 8770 9090
ENTRYPOINT ["python", "-m", "evermatter.cloud_executor_service"]

########################################################################
# Final: lean (target `lean`) — the DEFAULT stage (last in this file; see
# the top-of-file note). Base dependencies only: no torch, no
# sentence-transformers, no model download. EVERMATTER_DISABLE_EMBEDDINGS=1
# keeps search in keyword/BM25 mode. Opt into `ml` explicitly for hybrid
# search (`--target ml` at build time, or the published `:ml` tag).
########################################################################
FROM python:3.12-slim AS lean
COPY --from=builder-lean /app/.venv /app/.venv
COPY LICENSE /LICENSE

ENV PATH=/app/.venv/bin:$PATH \
    EVERMATTER_KEEP_VAULT_IN_FILES=1 \
    EVERMATTER_HOST=0.0.0.0 \
    EVERMATTER_LOG_DIR=/data/logs \
    EVERMATTER_DISABLE_EMBEDDINGS=1 \
    EVERMATTER_CONTAINER_VARIANT=lean

LABEL org.opencontainers.image.source="https://github.com/substrate-systems/evermatter" \
      org.opencontainers.image.licenses="FSL-1.1-ALv2 AND Apache-2.0" \
      org.opencontainers.image.description="Evermatter — local knowledge substrate for owned markdown/Obsidian vaults, exposed through MCP, REST, and CLI (lean: keyword/BM25 search, no torch, no model download)"

# No HEALTHCHECK here by design (design.md D5) — see the `ml` stage's comment
# above; the healthcheck lives in compose.yaml.
VOLUME /data
EXPOSE 8765
ENTRYPOINT ["evermatter"]
CMD ["--transport", "http", "--port", "8765"]
