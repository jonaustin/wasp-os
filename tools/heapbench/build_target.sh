#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# Build the heapbench 32-bit MicroPython target image: the unix port compiled
# -m32 (ELF32, struct.calcsize('P') == 4, the PineTime pointer width) with the
# whole watch module set frozen in, mirroring how the watch freezes its OS.
#
# Opt-in measurement tooling. Nothing under tools/heapbench/ is referenced by a
# normal wasp-os build, the simulator, or any freeze manifest; see
# docs/install.rst for requirements and limits.
#
# Usage:
#   build_target.sh --fixture <dir> --config <label> [--repo <dir>]
#
#     --fixture  pre-generated fixture root: wasp.toml, apps/, watch_faces/,
#                and wasp/ holding appregistry.py, version.py and apps/user/*.
#                (bench.py generates it with the real configure_wasp_apps.py.)
#     --config   label folded into the build cache key.
#     --repo     wasp-os checkout containing this script (default: auto).
#
# Output (build-heapbench/out-<hash>/, gitignored):
#   micropython         the 32-bit unix-port binary (run it under Docker or a
#                       matching linux/amd64 host; see docs/install.rst)
#   mpy-cross           compiles uploaded .mpy with -march=x86 (run via Docker)
#   FROZEN_MANIFEST     the generated freeze manifest
#   frozen-modules.txt  frozen module names (provenance)
#   provenance.json     revs, config hash, flags, frozen module names
#
# The toolchain image is linux/amd64 (Rosetta/QEMU on Apple Silicon);
# gcc-multilib provides -m32. Freeze and uploaded .mpy are both compiled with
# -march=x86 so frozen @micropython.native/@micropython.viper code (e.g. Game
# of Life) emits x86 emitter code, mirroring the watch's -march=armv7m freeze
# (wasp/boards/nrf52832/common.mk:27).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
FIXTURE=""
CONFIG="default"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --fixture) FIXTURE="$2"; shift 2 ;;
        --config)  CONFIG="$2";  shift 2 ;;
        --repo)    REPO_ROOT="$(cd "$2" && pwd)"; shift 2 ;;
        -h|--help) sed -n '3,40p' "$0"; exit 0 ;;
        *) echo "build_target.sh: unknown argument: $1" >&2; exit 2 ;;
    esac
done

[[ -n "$FIXTURE" ]] || { echo "build_target.sh: --fixture is required" >&2; exit 2; }
FIXTURE="$(cd "$FIXTURE" && pwd)"
[[ -f "$FIXTURE/wasp.toml" ]] || { echo "build_target.sh: no wasp.toml in fixture" >&2; exit 2; }

BUILD_ROOT="$REPO_ROOT/build-heapbench"
SRC="$BUILD_ROOT/src"
IMAGE_TAG="wasp-heapbench-target:latest"

# The watch module set to freeze, from the real pinetime manifest
# (wasp/boards/pinetime/manifest.py + wasp/boards/manifest_240x240.py) minus
# watch.py (the stand-in supplies it through sys.modules) and boot.py (the
# trace scripts are the startup here; the unix port does not auto-run a frozen
# boot.py). appregistry and version come from the fixture (generated), not the
# repo tree.
OS_MODULES=(
    draw565.py wasp.py shell.py ppg.py gadgetbridge.py
    icons.py widgets.py steplogger.py
    drivers/bma421.py drivers/battery.py drivers/cst816s.py drivers/hrs3300.py
    drivers/nor_flash.py drivers/nrf_rtc.py drivers/signal.py drivers/st7789.py
    drivers/vibrator.py
    apps/system/about.py apps/system/launcher.py apps/system/pager.py
    apps/system/software.py apps/system/settings.py apps/system/step_counter.py
    fonts/__init__.py fonts/clock.py fonts/clock_dual.py fonts/sans18.py
    fonts/sans24.py fonts/sans28.py fonts/sans36.py
)
TARGET_MODULES=(
    common.py lifecycle_lib.py software_lib.py workload_lib.py
    probe_on_demand.py standins/__init__.py
    standins/watch.py standins/machine.py
)

# --- pinned micropython revision -------------------------------------------
if [[ ! -e "$REPO_ROOT/micropython/wasp.py" && ! -f "$REPO_ROOT/micropython/py/mpstate.h" ]]; then
    echo "build_target.sh: micropython submodule not checked out; run:" >&2
    echo "  git submodule update --init micropython" >&2
    exit 3
fi
MP_SHA="$(git -C "$REPO_ROOT/micropython" rev-parse HEAD)"

# manifest.mk's frozen rule requires lib/micropython-lib/README.md to exist
# (the c_module scan is skipped when it is absent, and our manifest requires()
# nothing, so the library content itself is unused -- only the marker matters).
if [[ ! -e "$REPO_ROOT/micropython/lib/micropython-lib/README.md" ]]; then
    echo "build_target.sh: initialising micropython-lib submodule (network on first run)..." >&2
    git -C "$REPO_ROOT/micropython" submodule update --init --depth 1 lib/micropython-lib
fi

# --- assemble a self-contained source tree under build-heapbench/src --------
mkdir -p "$SRC"
# The host's own build output must never ride along: a 64-bit
# ports/unix/build-standard/ or mpy-cross/build copied in here would be
# considered up to date by the -m32 build below (MicroPython's rules do not
# track flag changes) and poison the link. rsync --delete does not remove
# excluded directories already present in $SRC, so they are removed too.
rsync -a --delete --exclude '.git' \
    --exclude 'ports/unix/build-*' --exclude 'mpy-cross/build' \
    "$REPO_ROOT/micropython/" "$SRC/micropython/"
rsync -a --delete --exclude '.git' "$REPO_ROOT/wasp/" "$SRC/wasp/"
rm -rf "$SRC/micropython/ports/unix"/build-* "$SRC/micropython/mpy-cross/build"
rm -rf "$SRC/fixture" "$SRC/target"
cp -R "$FIXTURE" "$SRC/fixture"
rm -rf "$SRC/target"
cp -R "$SCRIPT_DIR/target" "$SRC/target"

# --- generate the freeze manifest, frozen module list, and config hash ------
python3 - "$SRC" "$FIXTURE" "$MP_SHA" "$CONFIG" "${OS_MODULES[*]}" "${TARGET_MODULES[*]}" <<'PY'
import hashlib
import os
import sys

src, fixture, mp_sha, config = sys.argv[1:5]
os_modules = sys.argv[5].split()
target_modules = sys.argv[6].split()


def module_name(rel):
    """freeze() names a module after its path relative to the base, with
    __init__.py collapsing to the package name (as fonts/__init__.py -> fonts)."""
    name = rel[:-3] if rel.endswith('.py') else rel
    name = name.replace('/', '.')
    if name.endswith('.__init__'):
        name = name[: -len('.__init__')]
    return name


# User apps the fixture generated (configure_wasp_apps.py copied them to
# wasp/apps/user/). Listed explicitly so the frozen set is exact.
user_dir = os.path.join(src, 'fixture', 'wasp', 'apps', 'user')
user_apps = sorted(f for f in os.listdir(user_dir) if f.endswith('.py'))
fixture_modules = ['appregistry.py', 'version.py'] + \
    ['apps/user/' + f for f in user_apps]

# --- config hash: everything that changes the frozen image -----------------
h = hashlib.sha256()
h.update(mp_sha.encode())
h.update(('\x00' + config).encode())
with open(os.path.join(fixture, 'wasp.toml'), 'rb') as f:
    h.update(f.read())


def feed(base, rels):
    for rel in rels:
        p = os.path.join(base, rel)
        h.update(('\x00' + rel).encode())
        with open(p, 'rb') as f:
            h.update(f.read())


feed(os.path.join(src, 'wasp'), os_modules)
feed(os.path.join(src, 'fixture', 'wasp'), fixture_modules)
feed(os.path.join(src, 'target'), target_modules)
config_hash = h.hexdigest()[:16]

# --- the freeze manifest (paths relative to this manifest's directory) ------
def fmt(items):
    return ', '.join("'%s'" % i for i in items)


lines = [
    '# Generated by tools/heapbench/build_target.sh -- do not edit.',
    '# Freezes the full watch module set (minus watch.py/boot.py) plus the',
    '# fixture user apps and the heapbench target scripts. See provenance.json',
    '# for the frozen module names, revs and freeze flags.',
    '',
    "# OS + system apps + fonts + drivers, from the repo wasp/ tree.",
    "freeze('wasp', [%s], opt=3)" % fmt(os_modules),
    '',
    "# Generated registry/version + the fixture's user apps.",
    "freeze('fixture/wasp', [%s], opt=3)" % fmt(fixture_modules),
    '',
    "# heapbench target helpers (never imported by a shipped build).",
    "freeze('target', [%s], opt=3)" % fmt(target_modules),
    '',
]
# NB: the file must end in .py -- makemanifest.execute() only reads a manifest
# as a *file* when the name ends in .py; otherwise it exec()s the name as code.
with open(os.path.join(src, 'frozen_manifest.py'), 'w') as f:
    f.write('\n'.join(lines))

# --- frozen module names (provenance) --------------------------------------
names = set()
for rel in os_modules:
    names.add(module_name(rel))
for rel in fixture_modules:
    names.add(module_name(rel))
for rel in target_modules:
    names.add(module_name(rel))
with open(os.path.join(src, 'frozen-modules.txt'), 'w') as f:
    f.write('\n'.join(sorted(names)) + '\n')

with open(os.path.join(src, '.config-hash'), 'w') as f:
    f.write(config_hash + '\n')

sys.stderr.write('config hash: %s\n' % config_hash)
PY

CONFIG_HASH="$(cat "$SRC/.config-hash")"
OUT="$BUILD_ROOT/out-$CONFIG_HASH"

# --- toolchain image --------------------------------------------------------
# Before the cached-build exit: a restored out-<hash> (e.g. from CI's cache)
# skips the build below, but mpy-cross and the tests still docker run this
# image, so it must exist on every path.
if ! docker image inspect "$IMAGE_TAG" >/dev/null 2>&1; then
    echo "build_target.sh: building toolchain image $IMAGE_TAG (network on first run)..." >&2
    docker build --platform linux/amd64 -f "$SCRIPT_DIR/Dockerfile.target" -t "$IMAGE_TAG" "$SCRIPT_DIR"
fi

# --- cached? ----------------------------------------------------------------
if [[ -x "$OUT/micropython" && -f "$OUT/.built" ]]; then
    echo "build_target.sh: cached build for config $CONFIG_HASH ($OUT)" >&2
    exit 0
fi

# --- build mpy-cross + the 32-bit port with the frozen manifest -------------
mkdir -p "$OUT"
echo "build_target.sh: building 32-bit target (first run compiles MicroPython)..." >&2
docker run --rm --platform linux/amd64 \
    -v "$BUILD_ROOT:/build" \
    -w /build/src/micropython/ports/unix \
    --user "$(id -u):$(id -g)" -e HOME=/tmp -e TMPDIR=/tmp \
    "$IMAGE_TAG" \
    bash -ec '
        set -e
        make -C /build/src/micropython/mpy-cross -j"$(nproc)" >/tmp/mpycross.log 2>&1 \
            || { cat /tmp/mpycross.log; exit 1; }
        make MICROPY_PY_FFI=0 MICROPY_PY_BTREE=0 MICROPY_SSL_MBEDTLS=0 MICROPY_PY_SSL=0 \
             CFLAGS_EXTRA="-m32" LDFLAGS_EXTRA="-m32" \
             FROZEN_MANIFEST=/build/src/frozen_manifest.py \
             MPY_CROSS_FLAGS="-march=x86" \
             -j"$(nproc)"
    '

# --- collect artifacts + provenance -----------------------------------------
cp "$SRC/micropython/ports/unix/build-standard/micropython" "$OUT/micropython"
cp "$SRC/micropython/mpy-cross/build/mpy-cross" "$OUT/mpy-cross"
cp "$SRC/frozen_manifest.py" "$OUT/frozen_manifest.py"
cp "$SRC/frozen-modules.txt" "$OUT/frozen-modules.txt"

REPO_SHA="$(git -C "$REPO_ROOT" rev-parse HEAD)"
REPO_DESCRIBE="$(git -C "$REPO_ROOT" describe --tags --always --dirty 2>/dev/null || echo unknown)"
python3 - "$OUT" "$REPO_ROOT" "$REPO_SHA" "$REPO_DESCRIBE" "$MP_SHA" "$CONFIG" "$CONFIG_HASH" "$FIXTURE" <<'PY'
import hashlib
import json
import os
import sys

out, repo, repo_sha, repo_describe, mp_sha, config, config_hash, fixture = sys.argv[1:9]

with open(os.path.join(out, 'frozen-modules.txt')) as f:
    frozen = [line.strip() for line in f if line.strip()]


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


reg = os.path.join(fixture, 'wasp', 'appregistry.py')
prov = {
    'config': config,
    'config_hash': config_hash,
    'repo': {
        'sha': repo_sha,
        'describe': repo_describe,
    },
    'micropython_sha': mp_sha,
    'wasp_toml_sha256': sha256_file(os.path.join(fixture, 'wasp.toml')),
    'appregistry_sha256': sha256_file(reg) if os.path.exists(reg) else None,
    'emitter': {
        'MICROPY_EMIT_X86': 1,
        'note': '-m32 defines __i386__ -> MICROPY_EMIT_X86=1 (ports/unix/mpconfigport.h)',
    },
    'freeze_flags': {
        'frozen': '-march=x86 (mirrors watch -march=armv7m, wasp/boards/nrf52832/common.mk:27)',
        'uploaded': '-march=x86',
    },
    'frozen_module_count': len(frozen),
    'frozen_modules': frozen,
    'excluded_from_freeze': ['watch.py (stand-in via sys.modules)', 'boot.py (trace scripts are startup)'],
}
with open(os.path.join(out, 'provenance.json'), 'w') as f:
    json.dump(prov, f, indent=2, sort_keys=True)
    f.write('\n')
PY

touch "$OUT/.built"
chmod +x "$OUT/micropython" "$OUT/mpy-cross"
echo "build_target.sh: built $OUT" >&2