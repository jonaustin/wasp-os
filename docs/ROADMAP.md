# Roadmap

## Goals

- Provide MicroPython firmware for hackable nRF52 smart watches, especially the PineTime and Colmi P8, with watch faces, utilities, games and continued access to the MicroPython REPL.
- Make writing, changing and remixing applications easy and fun, with simulator and on-device testing.
- Keep custom builds and updates practical on memory-constrained watches, with a robust bootloader and recoverable updates.

Success looks like installing or updating a watch with [wasptool](https://github.com/wasp-os/wasp-os/blob/main/README.rst) and running the selected apps and watch faces while retaining REPL access for development.

## Next

- [Improve heart-rate detection](https://github.com/wasp-os/wasp-os/issues); the [0.5 release notes](https://github.com/wasp-os/wasp-os/blob/main/tools/site/news/wasp-os-0.5.md) say a better algorithm is in progress for a later release.
- Keep more apps enabled and usable on PineTime by reducing idle RAM and loading apps on demand ([why, and what changes](ON-DEMAND-APPS.md)); a reproducible 32-bit heap baseline and capacity benchmark, runnable without a watch, are in [tools/heapbench](https://github.com/wasp-os/wasp-os/tree/main/tools/heapbench).

## Candidates

## Ruled out

- 2026-12-18: Building standard Senbono K9 firmware — release 0.5 no longer builds it; a maintainer would need to take it over.

## Open questions

## Decisions
