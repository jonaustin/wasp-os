#!/usr/bin/env bash
# Build the wasp-os main OS image inside the firmware Docker image. This is
# not meant to be run by hand; tools/firmware.sh runs it.
#
#   SRC      the checkout, mounted read-only (default /src)
#   OUT      where the package and build.log go (default /out)
#   VERSION  the version to put in the package name
#
# The checkout is built on a copy under /work: it is mounted read-only, and
# it may hold a macOS mpy-cross and object files this image cannot use.
# Everything the build prints goes to $OUT/build.log; stdout carries only
# the lines tools/firmware.sh reads, so the compiler output stays hidden.
set -uo pipefail

SRC=${SRC:-/src}
OUT=${OUT:-/out}
VERSION=${VERSION:-unknown}
WORK=/work
LOG=$OUT/build.log

# Print what wasp.toml selects: the apps, and the faces with the one the
# watch starts on marked, as tools/configure_wasp_apps.py picks it.
read_config() {
    python3 - "$SRC/wasp.toml" <<'PY'
import os
import sys
import tomllib

path = sys.argv[1]
try:
    with open(path, 'rb') as config_file:
        config = tomllib.load(config_file)
except FileNotFoundError:
    print('ERROR=wasp.toml is missing')
    sys.exit(1)
except tomllib.TOMLDecodeError as error:
    print(f'ERROR=wasp.toml is not valid TOML: {error}')
    sys.exit(1)

apps = config.get('app') or []
faces = config.get('watchface') or []
if not apps:
    print('ERROR=wasp.toml names no [[app]]')
    sys.exit(1)
if not faces:
    print('ERROR=wasp.toml names no [[watchface]]: the watch needs one')
    sys.exit(1)

for entry in apps + faces:
    source = entry.get('file')
    if not isinstance(source, str) or not os.path.isfile(os.path.join(
            os.path.dirname(path), source)):
        print(f'ERROR=wasp.toml names a missing file: {source}')
        sys.exit(1)

# tools/configure_wasp_apps.py starts the last face marked default, and the
# first one when none is.
default = faces[0]
for face in faces:
    if face.get('default'):
        default = face

def name(entry):
    return os.path.basename(entry['file'])[:-3]


print('APPS=' + ','.join(name(entry) for entry in apps))
print('FACES=' + ','.join(
    name(entry) + (' (default)' if entry is default else '') for entry in faces))
PY
}

if [ "${1-}" = --validate-only ]; then
    read_config
    exit $?
fi

mkdir -p "$OUT"
: >"$LOG"

if ! config=$(read_config); then
    printf '%s\n' "$config"
    exit 1
fi

# Not the working directory itself: rsync's receiver needs a cwd that exists.
cd / || exit 1
rm -rf "$WORK"
mkdir -p "$WORK"
if ! rsync -a \
        --exclude '.git' \
        --exclude '.venv' \
        --exclude 'build-*' \
        --exclude 'micropython/mpy-cross/build' \
        "$SRC/" "$WORK/"; then
    echo 'ERROR=the checkout could not be copied into the container'
    exit 1
fi

cd "$WORK" || exit 1

# Keep stdout for the contract lines and send the build's own output, which
# is long and unreadable here, to the log.
exec 3>&1
exec >"$LOG" 2>&1

if ! uv run --no-group sim make VERSION="$VERSION" -j"$(nproc)" \
        BOARD=pinetime micropython; then
    # A full flash reports itself in the log, which tools/firmware.sh reads.
    exit 1
fi

package=build-pinetime/wasp-os-pinetime-"$VERSION".zip
if [ ! -f "$package" ]; then
    echo 'ERROR=the build finished without a package' >&3
    exit 1
fi
cp "$package" "$OUT/" || exit 1

# The linker script sets _unused_flash_len to the unused FLASH_TEXT bytes,
# so the symbol's value is how much flash is left.
elf=micropython/ports/nrf/build-pinetime-s132/firmware.elf
free=$(arm-none-eabi-nm "$elf" 2>/dev/null |
    awk '$3 == "_unused_flash_len" { print $1; exit }')
if [ -z "$free" ]; then
    free=$(arm-none-eabi-readelf -sW "$elf" 2>/dev/null |
        awk '/_unused_flash_len/ { print $2; exit }')
fi
if [[ $free =~ ^[0-9a-fA-F]+$ ]]; then
    free=$((16#$free))
else
    free=unknown
fi

printf '%s\n' "$config" >&3
echo "PACKAGE=$(basename "$package")" >&3
echo "FREE_FLASH=$free" >&3
