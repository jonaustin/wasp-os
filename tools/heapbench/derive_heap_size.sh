#!/usr/bin/env bash
# Derive the PineTime MicroPython heap limit from the checked-in linker
# scripts and record it (plus provenance) for the heapbench target.
#
#   tools/heapbench/derive_heap_size.sh [--out build-heapbench/heap-size.txt]
#
# Why this is a linker constant, not a build output
# --------------------------------------------------
# The nRF52832 heap is laid out by four scripts, in the order LD_FILE lists
# them (wasp/boards/nrf52832/common.mk:23):
#
#   micropython/ports/nrf/boards/nrf52832_512k_64k.ld  _ram_size = 64K
#     (wasp/boards/nrf52832/nrf52832.ld overrides the board values)
#   wasp/boards/nrf52832/nrf52832.ld                   _stack_size = 8K
#   wasp/boards/nrf52832/sdram.ld                      _sd_ram = 0x2a00
#   micropython/ports/nrf/boards/memory.ld             _heap_end = _ram_end - _stack_size
#   wasp/boards/nrf52832/heap.ld                       _heap_start = MAX(_ebss, _pnvram+32)
#                                                      _heap_size  = _heap_end - _heap_start
#
# heap.ld asserts `_ebss <= _pnvram`, so for every build that links,
# `_heap_start = _pnvram + 32` exactly -- the MAX never picks _ebss. Every
# input (_ram_size, _stack_size, _sd_ram, _pnvram) is a literal in those
# scripts, so _heap_size is a constant of the board configuration, independent
# of the application, the frozen app set and wasp.toml. Deriving it here needs
# no Arm toolchain and no firmware build, which makes it reproducible on any
# host; the value is cross-checked against a built firmware.elf when one is
# present (see --elf).
#
# Output: a text file with the derived values, the inputs they came from (with
# file:line citations), the repo/submodule revisions and the wasp.toml hash.
set -euo pipefail

repo=$(cd -- "$(dirname -- "$0")/../.." && pwd)
out=$repo/build-heapbench/heap-size.txt
elf=""

while [ $# -gt 0 ]; do
    case "$1" in
        --out) out=$2; shift 2 ;;
        --elf) elf=$2; shift 2 ;;
        -h|--help) sed -n '2,40p' "$0"; exit 0 ;;
        *) echo "derive_heap_size.sh: unknown argument: $1" >&2; exit 2 ;;
    esac
done

mkdir -p -- "$(dirname -- "$out")"

# Parse the four constants out of the linker scripts. Each grep is anchored so
# a renamed or missing symbol fails loudly instead of silently computing a
# wrong heap size.
ld_get() {  # ld_get <file> <symbol> -> value token
    local file=$1 sym=$2 line
    line=$(rg --no-line-number -N "^${sym}[[:space:]]*=" "$file" | head -1) \
        || { echo "derive_heap_size.sh: ${sym} not found in ${file}" >&2; exit 3; }
    [ -n "$line" ] || { echo "derive_heap_size.sh: ${sym} not found in ${file}" >&2; exit 3; }
    echo "${line#*=}" | tr -d ' ;' | sed 's#/\*.*##' | tr -d '[:space:]'
}

nrf_ld=$repo/wasp/boards/nrf52832/nrf52832.ld
sdram_ld=$repo/wasp/boards/nrf52832/sdram.ld
heap_ld=$repo/wasp/boards/nrf52832/heap.ld
memory_ld=$repo/micropython/ports/nrf/boards/memory.ld
common_ld=$repo/micropython/ports/nrf/boards/common.ld

ram_size_tok=$(ld_get "$nrf_ld" _ram_size)     # e.g. 64K
stack_tok=$(ld_get "$nrf_ld" _stack_size)      # e.g. 8K
sd_ram_tok=$(ld_get "$sdram_ld" _sd_ram)       # e.g. 0x2a00
pnvram_tok=$(ld_get "$heap_ld" _pnvram)        # e.g. 0x200039c0

# Confirm the two structural facts the constant derivation rests on, so a
# future edit to memory.ld/heap.ld cannot make this script lie.
rg -q '^_heap_end[[:space:]]*=[[:space:]]*_ram_end[[:space:]]*-[[:space:]]*_stack_size' "$memory_ld" \
    || { echo "derive_heap_size.sh: memory.ld no longer defines _heap_end = _ram_end - _stack_size" >&2; exit 3; }
rg -q '^_ram_end[[:space:]]*=[[:space:]]*ORIGIN\(RAM\)[[:space:]]*\+[[:space:]]*LENGTH\(RAM\)' "$common_ld" \
    || { echo "derive_heap_size.sh: common.ld no longer defines _ram_end = ORIGIN(RAM)+LENGTH(RAM)" >&2; exit 3; }
rg -q 'ASSERT\(_ebss[[:space:]]*<=[[:space:]]*_pnvram' "$heap_ld" \
    || { echo "derive_heap_size.sh: heap.ld no longer asserts _ebss <= _pnvram; _heap_start is no longer constant" >&2; exit 3; }
rg -q '^_heap_start[[:space:]]*=[[:space:]]*MAX\(_ebss,[[:space:]]*_pnvram[[:space:]]*\+[[:space:]]*32\)' "$heap_ld" \
    || { echo "derive_heap_size.sh: heap.ld no longer defines _heap_start = MAX(_ebss, _pnvram+32)" >&2; exit 3; }

python3 - "$ram_size_tok" "$stack_tok" "$sd_ram_tok" "$pnvram_tok" "$out" "$repo" <<'PY'
import datetime
import hashlib
import os
import re
import subprocess
import sys

ram_tok, stack_tok, sd_tok, pnvram_tok, out, repo = sys.argv[1:7]


def num(tok):
    """Parse a linker-script integer literal: 0x.., decimal, or with K/M suffix."""
    tok = tok.strip()
    m = re.fullmatch(r"(0[xX][0-9a-fA-F]+|\d+)([KM]?)", tok)
    if not m:
        raise SystemExit(f"derive_heap_size.sh: cannot parse linker value {tok!r}")
    v = int(m.group(1), 0)
    suffix = m.group(2)
    if suffix == "K":
        v *= 1024
    elif suffix == "M":
        v *= 1024 * 1024
    return v


ram_size = num(ram_tok)
stack = num(stack_tok)
sd_ram = num(sd_tok)
pnvram = num(pnvram_tok)

# memory.ld: _head_ram = _sd_ram; _app_ram_start = 0x20000000 + _head_ram;
#            _app_ram_size = _ram_size - _head_ram; _ram_end = start + size.
head_ram = sd_ram
app_ram_start = 0x20000000 + head_ram
app_ram_size = ram_size - head_ram
ram_end = app_ram_start + app_ram_size
# memory.ld: _heap_end = _ram_end - _stack_size (heap.ld does not redefine it).
heap_end = ram_end - stack
# heap.ld: _heap_start = MAX(_ebss, _pnvram + 32); the link-time ASSERT
# `_ebss <= _pnvram` makes _pnvram + 32 the MAX for every linking build.
heap_start = pnvram + 32
heap_size = heap_end - heap_start

repo_head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                           text=True, check=True, cwd=repo).stdout.strip()


def sub_rev(path):
    r = subprocess.run(["git", "rev-parse", f"HEAD:{path}"],
                       capture_output=True, text=True, cwd=repo)
    return r.stdout.strip() if r.returncode == 0 else "absent"


mp_rev = sub_rev("micropython")

wasp_toml = open(os.path.join(repo, "wasp.toml"), "rb").read()
wasp_toml_hash = hashlib.sha256(wasp_toml).hexdigest()

lines = [
    "# PineTime MicroPython heap limit, derived from the checked-in linker",
    "# scripts (see derive_heap_size.sh header for the script order and the",
    "# argument that _heap_size is a board constant, not a build output).",
    f"generated_utc={datetime.datetime.now(datetime.timezone.utc).isoformat()}",
    f"repo_head={repo_head}",
    f"micropython_rev={mp_rev}",
    f"wasp_toml_sha256={wasp_toml_hash}",
    "",
    "# inputs (file: symbol = token)",
    f"ram_size={ram_size}  # wasp/boards/nrf52832/nrf52832.ld: _ram_size = {ram_tok}",
    f"stack_size={stack}  # wasp/boards/nrf52832/nrf52832.ld: _stack_size = {stack_tok}",
    f"sd_ram={sd_ram}  # wasp/boards/nrf52832/sdram.ld: _sd_ram = {sd_tok}",
    f"pnvram={pnvram}  # wasp/boards/nrf52832/heap.ld: _pnvram = {pnvram_tok}",
    "",
    "# derived linker symbols",
    f"_head_ram={head_ram}  # = _sd_ram (memory.ld)",
    f"_app_ram_start={app_ram_start:#x}  # = 0x20000000 + _head_ram (memory.ld)",
    f"_app_ram_size={app_ram_size:#x}  # = _ram_size - _head_ram (memory.ld)",
    f"_ram_end={ram_end:#x}  # = ORIGIN(RAM) + LENGTH(RAM) (common.ld)",
    f"_heap_end={heap_end:#x}  # = _ram_end - _stack_size (memory.ld)",
    f"_heap_start={heap_start:#x}  # = MAX(_ebss, _pnvram+32) = _pnvram+32 (heap.ld; ASSERT _ebss<=_pnvram)",
    f"_heap_size={heap_size}  # = _heap_end - _heap_start (heap.ld); {heap_size/1024:.2f} KiB, {heap_size/1000:.1f} kB",
    "",
    f"heap_size_bytes={heap_size}",
]
with open(out, "w") as fh:
    fh.write("\n".join(lines) + "\n")
print(f"derive_heap_size.sh: _heap_size = {heap_size} bytes -> {out}")
PY

# Optional cross-check: if a built firmware.elf is given (or found), read the
# linker-computed _heap_size symbol and confirm it matches the derivation.
if [ -z "$elf" ]; then
    for cand in "$repo"/build-*/firmware.elf "$repo"/build/firmware.elf; do
        [ -f "$cand" ] && { elf=$cand; break; }
    done
fi
if [ -n "$elf" ] && [ -f "$elf" ]; then
    nm=""
    command -v arm-none-eabi-nm >/dev/null 2>&1 && nm=arm-none-eabi-nm
    if [ -z "$nm" ]; then
        # Fall back to the firmware image's toolchain if present.
        if docker image inspect wasp-firmware >/dev/null 2>&1; then
            nm="docker run --rm --platform linux/amd64 -v \"$repo:/src:ro\" wasp-firmware arm-none-eabi-nm"
        fi
    fi
    derived=$(rg -N '^heap_size_bytes=' "$out" | cut -d= -f2)
    if [ -n "$nm" ]; then
        echo "derive_heap_size.sh: cross-checking against $elf"
        # shellcheck disable=SC2086
        actual=$($nm "$elf" 2>/dev/null | awk '$3 == "_heap_size" { print $1; exit }')
        if [ -n "$actual" ]; then
            actual=$((16#${actual}))
            if [ "$actual" = "$derived" ]; then
                echo "derive_heap_size.sh: firmware.elf _heap_size = $actual (matches derivation)"
            else
                echo "derive_heap_size.sh: WARNING firmware.elf _heap_size = $actual but derived $derived" >&2
            fi
        else
            echo "derive_heap_size.sh: _heap_size symbol not found in $elf" >&2
        fi
    else
        echo "derive_heap_size.sh: no arm-none-eabi-nm available; skipping elf cross-check"
    fi
fi