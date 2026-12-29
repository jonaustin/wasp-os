# The build environment for tools/firmware.sh: everything needed to build the
# wasp-os main OS image, so a build needs Docker and nothing else.
FROM ubuntu:24.04

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
        build-essential \
        python3 \
        rsync \
        unzip \
        wget \
        gcc-arm-none-eabi \
        picolibc-arm-none-eabi && \
    rm -rf /var/lib/apt/lists/*

# uv fetches the Python the build tools run on, and the packages that package
# the firmware.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# The checkout is mounted from whoever ran Docker, which git would otherwise
# refuse as owned by someone else.
RUN git config --global --add safe.directory '*'

WORKDIR /work
