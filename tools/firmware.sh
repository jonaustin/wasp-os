#!/usr/bin/env bash
# Build the wasp-os main OS image for the PineTime from wasp.toml, and
# install it on the watch.
#
#   tools/firmware.sh              build, show the summary, ask, install
#   tools/firmware.sh --build-only build and show the summary
#   tools/firmware.sh --yes        build and install without asking
#
# After a successful install it asks the watch to move any app or watch face
# it has as an upload and the new firmware now has built in to the built-in
# copy, and to delete the upload ("wasptool app switch").
#
# It needs Docker for the build and wasptool for the install, nothing else:
# the Arm toolchain lives in the image built from tools/firmware.Dockerfile.
# Run it from any directory; every path is resolved from the checkout this
# script sits in, which it never writes to (the build happens on a copy, in
# the container, and the wasptool environment goes under build-pinetime/).
set -euo pipefail

repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
outdir=$repo/build-pinetime
log=$outdir/build.log
rellog=build-pinetime/build.log
dockerfile=$repo/tools/firmware.Dockerfile

usage() {
    cat <<'EOF'
Build the wasp-os main OS image for the PineTime and install it on the watch.

Usage: tools/firmware.sh [--build-only] [--yes]

  --build-only  build and show the summary; install nothing
  --yes         install without asking

The build runs in Docker (tools/firmware.Dockerfile); the install needs
wasptool. The package is left in build-pinetime/ and the full compiler
output in build-pinetime/build.log.

After the install, any app or watch face the watch has as an upload and the
firmware now has built in is moved to the built-in copy and the upload is
deleted; --yes answers that question too, and the watch is not contacted at
all with --build-only.
EOF
}

die() {
    echo "$@" >&2
    exit 1
}

# Bytes as KiB with one decimal, rounded up, so a size is never understated.
kilobytes() {
    local tenths=$(( ($1 * 10 + 1023) / 1024 ))
    echo "$((tenths / 10)).$((tenths % 10))"
}

# Print "  Apps    a, b, c", wrapping at commas so no line passes 80 columns.
print_list() {
    local label=$1 items=$2 prefix indent line='' item
    printf -v prefix '  %-8s' "$label"
    indent='          '
    local IFS=','
    for item in $items; do
        item=${item#"${item%%[![:space:]]*}"}
        [ -n "$item" ] || continue
        if [ -z "$line" ]; then
            line=$prefix$item
        elif [ $(( ${#line} + 2 + ${#item} )) -le 80 ]; then
            line=$line', '$item
        else
            echo "$line,"
            line=$indent$item
        fi
    done
    if [ -n "$line" ]; then
        echo "$line"
    fi
}

build_only=0
install_yes=0
while [ $# -gt 0 ]; do
    case $1 in
        --build-only) build_only=1 ;;
        --yes) install_yes=1 ;;
        -h | --help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
    shift
done

command -v docker >/dev/null 2>&1 || die 'Docker is not installed.'
docker info >/dev/null 2>&1 || die 'Docker is not running.'

if [ $build_only -eq 0 ] && ! command -v wasptool >/dev/null 2>&1; then
    die 'wasptool is not installed. Install it with: uv tool install wasptool'
fi

# The container builds a copy of the checkout without .git, so it cannot run
# "make submodules" itself: the submodules must already be here. These are
# the ones the main OS image uses; the bootloader's and reloader's are not
# built, so they are not asked for.
uninitialised=$({
    git -C "$repo" submodule status micropython wasp/modules/bma42x-upy 2>/dev/null
    git -C "$repo/micropython" submodule status \
        lib/CMSIS_6 lib/micropython-lib lib/nrfx lib/tinyusb 2>/dev/null
    git -C "$repo/wasp/modules/bma42x-upy" submodule status 2>/dev/null
} | grep '^-' || true)
if [ -n "$uninitialised" ]; then
    die 'Submodules are missing. Fetch them with: make submodules'
fi

# As the Makefile computes it, so the package is named as a host build names it.
version=$(git -C "$repo" describe --tags --always --dirty 2>/dev/null || echo unknown)
version=${version#v}

mkdir -p "$outdir"

# One image per Dockerfile: editing it builds a new one, and nothing else
# pays for a build that changes nothing.
image=wasp-os-firmware:$(cksum <"$dockerfile" | tr -d '[:space:]')
if ! docker image inspect "$image" >/dev/null 2>&1; then
    echo "Creating the build image, once ($image)"
    buildlog=$outdir/image-build.log
    if ! docker build -f "$dockerfile" -t "$image" "$repo/tools" >"$buildlog" 2>&1; then
        tail -n 15 "$buildlog" >&2
        die 'Could not create the build image.'
    fi
fi

: >"$log"

status=0
output=$(docker run --rm \
    -v "$repo":/src:ro \
    -v "$outdir":/out \
    -e VERSION="$version" \
    "$image" bash /src/tools/firmware-build.sh 2>&1) || status=$?

field() {
    printf '%s\n' "$output" | sed -n "s/^$1=//p" | tail -n 1
}

if [ $status -ne 0 ]; then
    if grep -q "region \`FLASH_TEXT' overflowed by" "$log" 2>/dev/null; then
        over=$(grep -o "overflowed by [0-9]* bytes" "$log" | tail -n 1 |
            grep -o '[0-9]*' | tail -n 1)
        echo "Too big by $(kilobytes "$over") KB: remove some apps or faces from wasp.toml." >&2
        echo "Nothing was installed. Log: $rellog" >&2
        exit 1
    fi
    message=$(field ERROR)
    if [ -n "$message" ]; then
        echo "$message" >&2
    elif [ -s "$log" ]; then
        echo "The build failed. Log: $rellog" >&2
    else
        echo 'The build failed.' >&2
        printf '%s\n' "$output" | tail -n 10 >&2
    fi
    exit 1
fi

apps=$(field APPS)
faces=$(field FACES)
package=$(field PACKAGE)
free=$(field FREE_FLASH)

echo 'Built in'
print_list Apps "$apps"
print_list Faces "$faces"
if [ -n "$free" ] && [ "$free" != unknown ]; then
    echo "Flash     $(kilobytes "$free") KB free"
else
    echo 'Flash     n/a'
fi
echo "Package   build-pinetime/$package"

if [ $build_only -eq 1 ]; then
    exit 0
fi
if [ $install_yes -eq 0 ]; then
    if [ ! -t 0 ]; then
        echo 'Nothing installed.'
        exit 0
    fi
    echo
    printf 'Install on the watch? [y/N] '
    answer=''
    read -r answer || answer=''
    echo
    case $answer in
        y | Y | yes | YES | Yes) ;;
        *) echo 'Nothing installed.'; exit 0 ;;
    esac
fi

# Exactly the package this run built, and by absolute path so the command
# works from any directory.
packagepath=$outdir/$package
if wasptool ota "$packagepath"; then
    echo "Installed build-pinetime/$package"
else
    echo 'The install failed. The watch may be waiting in its bootloader.' >&2
    echo 'Try again with:' >&2
    printf '  wasptool ota %q\n' "$packagepath" >&2
    exit 1
fi

# The uploads that are now built in. This step needs a wasptool with the
# "app" commands, which a wasptool installed from PyPI before them does not
# have, so the copy in this checkout is run instead; its environment goes
# under build-pinetime/, never into the checkout.
switch_tool=
if wasptool app switch --help >/dev/null 2>&1; then
    switch_tool=wasptool
elif command -v uv >/dev/null 2>&1; then
    switch_tool=uv
fi

switch_step() {
    if [ "$switch_tool" = uv ]; then
        UV_PROJECT_ENVIRONMENT=$outdir/wasptool \
            uv run --frozen --project "$repo/tools/wasptool" wasptool \
            app switch "$@"
    else
        wasptool app switch "$@"
    fi
}

switch_status=0
if [ -z "$switch_tool" ]; then
    echo 'Moving uploads to the built-in copies needs a wasptool with the' >&2
    echo 'app commands: install the one in this checkout with:' >&2
    printf '  uv tool install %q\n' "$repo/tools/wasptool" >&2
else
    if [ $install_yes -eq 1 ]; then
        switch_step --yes || switch_status=1
    else
        switch_step || switch_status=1
    fi
    if [ $switch_status -ne 0 ]; then
        # The install worked: say so, and how to do this part again
        echo 'The firmware is installed, but this step was not done.' >&2
        echo 'Run just this step with:' >&2
        printf '  ' >&2
        if [ "$switch_tool" = uv ]; then
            printf 'UV_PROJECT_ENVIRONMENT=%q uv run --frozen --project %q ' \
                "$outdir/wasptool" "$repo/tools/wasptool" >&2
        fi
        printf 'wasptool app switch' >&2
        if [ $install_yes -eq 1 ]; then
            printf ' --yes' >&2
        fi
        echo >&2
    fi
fi
